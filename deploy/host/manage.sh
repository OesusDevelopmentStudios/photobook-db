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
#   kind=library_dir or data_dir, value=<folder>   move the library or the database there: an empty or new folder
#       in your home folder, /mnt, /media, /run/media or /srv. On the same file system it is renamed; otherwise
#       copied, compared file by file, and the old copy removed once the server runs with the new one.
#   kind=update, value=<version>   update the server to that release: download it while the old one runs, back up
#       the database (the last 3 backups are kept), restart; if it does not start, the old version and the database
#       as it was come back. Afterwards the helper replaces itself with the one in the new image.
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
FOLDER_WAIT=1800  # after a move; at its first start the server's files in the new folder are labelled for SELinux
UPDATE_WAIT=600  # after an update; a new version may migrate the database first
BACKUPS_KEPT=3
HELPER="$HOME/.local/libexec/photobook-db/manage.sh"  # as install.sh installs it
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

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
phase=""  # while working: stopping, moving, copying, checking, downloading, backing up or starting
progress_done=""  # while copying: bytes copied; while checking: files read, in both folders
progress_total=""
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
        printf '  "phase": %s,\n' "$(json_string_or_null "$phase")"
        if [ -n "$progress_total" ]; then
            printf '  "progress": {"done": %s, "total": %s},\n' "${progress_done:-0}" "$progress_total"
        else
            printf '  "progress": null,\n'
        fi
        printf '  "outcome": %s,\n' "$(json_string_or_null "$outcome")"
        printf '  "message": %s,\n' "$(json_string_or_null "$message")"
        printf '  "finished_at": %s,\n' "$(json_string_or_null "$finished_at")"
        printf '  "log": [%s\n  ]\n' "$(log_tail)"
        printf '}\n'
    } >"$new_status"
    mv -fT "$new_status" "$MANAGE/status.json"
}

# done: carried out; refused: nothing was changed; failed: tried, and the old settings are back.
finish() {  # outcome, message (in parts, joined by spaces)
    outcome=$1
    shift
    message=$*
    finished_at=$(now)
    state=idle
    phase=""
    progress_total=""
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

# --- Moving the library or the database folder

stopped=no
move_mode=""  # rename or copy, from just before the server stops until the move is done or undone
move_old=""
move_new=""
new_existed=no
moved=no  # renamed already

# A path is the folder or inside it.
is_inside() {  # path, folder
    case $1 in
        "$2" | "$2"/*) return 0 ;;
    esac
    return 1
}

# The nearest part of a path that exists.
existing_part() {
    part=$1
    while [ ! -e "$part" ]; do part=$(dirname "$part"); done
    printf '%s' "$part"
}

# The unit with every folder at or inside the old one moved: the volumes (the database may be inside the library)
# and the library's path for the desktop app. Written as absolute paths.
moved_unit() {  # old folder, new folder
    awk -v old="$1" -v new="$2" -v home="$HOME" '
        function moved(path) {
            if (substr(path, 1, 3) == "%h/") path = home substr(path, 3)
            if (path == old) return new
            if (substr(path, 1, length(old) + 1) == old "/") return new substr(path, length(old) + 1)
            return ""
        }
        BEGIN { library = "Environment=PHOTOBOOK_HOST_LIBRARY_DIR=" }
        /^Volume=/ {
            volume = substr($0, 8)
            at = index(volume, ":")
            if (at > 0 && (to = moved(substr(volume, 1, at - 1))) != "") {
                print "Volume=" to substr(volume, at)
                next
            }
        }
        index($0, library) == 1 && (to = moved(substr($0, length(library) + 1))) != "" {
            print library to
            next
        }
        { print }' "$UNIT"
}

# Why the folder cannot take the library or the database; nothing if it can.
folder_problem() {  # new folder (absolute, links resolved), library or database
    case $1 in
        *[[:space:][:cntrl:]:%\\\"\'\$\`]*)
            printf '%s' "A folder for the server cannot contain spaces, quotes or any of : % \\ \$ \`."
            return
            ;;
    esac
    home=$(realpath -m "$HOME")
    allowed=no
    for root in "$home" /mnt /media /run/media /srv; do
        root=$(realpath -m "$root")
        case $1 in
            "$root"/*) allowed=yes ;;
        esac
    done
    if [ "$allowed" = no ]; then
        printf 'The %s must go into your home folder, /mnt, /media, /run/media or /srv.' "$2"
        return
    fi
    if [ -e "$1" ] && { [ ! -d "$1" ] || [ -n "$(ls -A "$1")" ]; }; then
        printf '%s is not an empty folder.' "$1"
    fi
}

# Runs a long step in the background, with its progress in status.json every 2 seconds, and returns its exit
# status. The step writes its process ID and, at its end, its exit status into files: polling a process ID cannot
# tell a finished step from a running one until the shell has reaped it. (The background shell has set -e too: a
# failed wait must not end it before it writes the status.)
watched() {  # function that measures how much is done, command...
    measure=$1
    shift
    rm -f "$work/step.pid" "$work/step.done"
    {
        "$@" &
        echo $! >"$work/step.pid"
        step_status=0
        wait $! || step_status=$?
        echo "$step_status" >"$work/step.done"
    } &
    ticks=0
    until [ -s "$work/step.done" ]; do
        sleep 0.2
        ticks=$((ticks + 1))
        if [ $((ticks % 10)) -eq 0 ]; then
            progress_done=$($measure)
            write_status
        fi
    done
    wait
    return "$(cat "$work/step.done")"
}

# A step still running when the move is undone, such as the copy: stopped before its folder is removed.
stop_step() {
    if [ -s "$work/step.pid" ] && [ ! -s "$work/step.done" ]; then
        kill "$(cat "$work/step.pid")" 2>/dev/null || true
        wait
    fi
}

file_bytes() { find "$1" -type f -printf '%s\n' 2>/dev/null | awk '{ bytes += $1 } END { print bytes + 0 }'; }

copied_bytes() { file_bytes "$move_new"; }

checked_files() { cat "$work/old.sums" "$work/new.sums" 2>/dev/null | wc -l; }

list_and_sum() {  # folder, old or new: names with their kind, and SHA-256 sums
    cd "$1" \
        && find . -printf '%y %p\n' | LC_ALL=C sort >"$work/$2.list" \
        && find . -type f -print0 | LC_ALL=C sort -z | xargs -0r sha256sum >"$work/$2.sums"
}

# The same files with the same contents in both folders.
same_content() {  # old, new
    progress_total=$((2 * $(find "$1" -type f | wc -l)))
    progress_done=0
    write_status
    watched checked_files list_and_sum "$1" old || return 1
    watched checked_files list_and_sum "$2" new || return 1
    [ "$(cat "$work/old.list" "$work/old.sums" | sha256sum)" = "$(cat "$work/new.list" "$work/new.sums" | sha256sum)" ]
}

# Back to how it was before the move: the old unit and folder, and the server started again if it was touched.
undo_move() {  # "wait" to wait for the health check
    stop_step
    server_touched=$stopped
    [ "$swapped" = no ] || server_touched=yes
    if [ "$server_touched" = yes ]; then
        systemctl --user stop "$SERVICE" || true
    fi
    if [ "$swapped" = yes ]; then
        put_unit "$work/old.container"
        swapped=no
    fi
    if [ "$move_mode" = copy ]; then
        rm -rf "$move_new"  # an empty folder before, or one made for the copy
        [ "$new_existed" = no ] || mkdir -p "$move_new"
    elif [ "$moved" = yes ]; then
        mv -T "$move_new" "$move_old" || log "could not rename $move_new back to $move_old"
        [ "$new_existed" = no ] || mkdir -p "$move_new"
    fi
    move_mode=""
    moved=no
    stopped=no
    [ "$server_touched" = yes ] || return 0

    if [ "${1:-}" = wait ]; then
        restart_and_wait "$FOLDER_WAIT" \
            || log "the server does not start with the old folders either; see journalctl --user -u $SERVICE"
    else
        systemctl --user daemon-reload
        systemctl --user restart "$SERVICE"
    fi
}

# Every check that can be made comes before the server stops; after that, any failure puts everything back.
move_folder() {  # /library or /data, the folder asked for
    if [ "$1" = /library ]; then name=library; else name=database; fi
    old=$(volume_source "$1")
    case $old in
        "") finish refused "The unit has no $name folder."; return ;;
        /*) ;;
        *) finish refused "The $name is in the Podman volume $(shown "$old"); move it by hand."; return ;;
    esac
    case $2 in
        /*) ;;
        *) finish refused "$(shown "$2") is not an absolute path."; return ;;
    esac

    new=$(realpath -m "$2")
    # Compared as the folders they are, whatever links the unit's paths go through
    if [ "$new" = "$(realpath -m "$old")" ]; then
        finish refused "The $name is in $new already."
        return
    fi
    if is_inside "$new" "$(realpath -m "$old")"; then
        finish refused "The $name cannot move into a folder inside itself."
        return
    fi
    problem=$(folder_problem "$new" "$name")
    if [ -n "$problem" ]; then
        finish refused "$problem"
        return
    fi
    if [ ! -d "$old" ]; then
        finish refused "The $name folder $old does not exist."
        return
    fi
    data=$(volume_source /data)
    if [ "$name" = library ] && [ -n "$data" ] && is_inside "$new" "$(realpath -m "$data")"; then
        finish refused "The library cannot go into the database folder."
        return
    fi

    mkdir "$work/unit"
    moved_unit "$old" "$new" >"$work/unit/$SERVICE.container"
    if ! unit_is_valid "$work/unit/$SERVICE.container"; then
        log "quadlet: $(head -c 2000 "$work/quadlet.out")"
        finish refused "Quadlet does not accept the unit with the $name in $new; nothing was changed."
        return
    fi

    # A rename within one file system (and one mount) is instant and needs no room; anything else is copied.
    target=$(existing_part "$new")
    if [ "$(stat -c '%d %m' "$old")" = "$(stat -c '%d %m' "$target")" ]; then
        mode=rename
    else
        mode=copy
        needed=$(du -sk "$old" | cut -f 1)
        needed=$((needed + needed / 100 + 102400))  # and a little to spare
        free=$(df -Pk "$target" | awk 'NR == 2 { print $4 }')
        if [ "$free" -lt "$needed" ]; then
            finish refused "There is not enough room for the $name in $new:" \
                "$((needed / 1024)) MB needed, $((free / 1024)) MB free."
            return
        fi
    fi

    if [ -e "$new" ]; then new_existed=yes; else new_existed=no; fi
    if [ "$mode" = copy ]; then
        if ! mkdir -p "$new" 2>/dev/null || ! touch "$new/.photobook-db-check" 2>/dev/null; then
            [ "$new_existed" = yes ] || rm -rf "$new"
            finish refused "The helper cannot write in $new."
            return
        fi
        rm -f "$new/.photobook-db-check"
    elif ! mkdir -p "$(dirname "$new")" 2>/dev/null || [ ! -w "$(dirname "$new")" ] \
        || [ ! -w "$(dirname "$old")" ]; then
        finish refused "The helper cannot move the $name from $old to $new: not allowed to write there."
        return
    fi

    log "moving the $name from $old to $new ($mode)"
    cp -p "$UNIT" "$work/old.container"
    move_mode=$mode
    move_old=$old
    move_new=$new
    phase=stopping
    write_status
    if ! systemctl --user stop "$SERVICE"; then
        undo_move
        finish failed "The server could not be stopped; the $name stays in $old."
        return
    fi
    stopped=yes

    if [ "$mode" = rename ]; then
        phase=moving
        write_status
        if ! mv -T "$old" "$new"; then
            undo_move wait
            finish failed "The $name could not be moved to $new; it stays in $old."
            return
        fi
        moved=yes
    else
        phase=copying
        progress_total=$(file_bytes "$old")
        progress_done=0
        write_status
        # Not cp -a: the files are yours anyway, and :Z labels them for the container at the next start.
        if ! watched copied_bytes cp -R --preserve=mode,timestamps "$old/." "$new/" 2>"$work/copy.err"; then
            log "copy: $(head -c 2000 "$work/copy.err")"
            undo_move wait
            finish failed "Copying the $name to $new failed; it stays in $old."
            return
        fi
        phase=checking
        write_status
        if ! same_content "$old" "$new"; then
            undo_move wait
            finish failed "The copy in $new differs from $old; the $name stays in $old."
            return
        fi
    fi

    phase=starting
    progress_total=""
    write_status
    swapped=yes
    put_unit "$work/unit/$SERVICE.container"
    if ! restart_and_wait "$FOLDER_WAIT"; then
        undo_move wait
        finish failed "The server did not start with the $name in $new; it is back in $old."
        return
    fi
    swapped=no
    stopped=no
    move_mode=""
    moved=no

    if [ "$mode" = copy ] && ! rm -rf "$old"; then
        finish "done" "The $name is now in $new." \
            "The old copy in $old could not be removed completely; remove it by hand."
        return
    fi
    finish "done" "The $name is now in $new."
}

# --- Updating the server

updating=no  # from the download until the new version runs, or the old one is back
update_image=""  # the unit's image, e.g. ghcr.io/…/photobook-db:latest
update_old_id=""  # the image the server runs now
retagged=no  # the unit's own tag names the new image (pulled with the same tag)
backup=""  # the database's backup, inside the data folder
update_restarted=no  # the server was restarted for the new version

# Run by the server's own Python, while it runs: VACUUM INTO writes a consistent copy, also with the write-ahead log.
# Prints the backup's name.
BACKUP_PYTHON='import datetime, os, sqlite3, photobook_db
data = os.environ.get("PHOTOBOOK_DATA_DIR", "/data")
os.makedirs(os.path.join(data, "backups"), exist_ok=True)
moment = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
name = "photobook-%s-%s.sqlite3" % (photobook_db.__version__, moment)
database = sqlite3.connect(os.path.join(data, "photobook.sqlite3"))
database.execute("VACUUM INTO ?", (os.path.join(data, "backups", name),))
print(name)'

server_version() {
    podman exec "$SERVICE" python3 -c 'import photobook_db; print(photobook_db.__version__)' 2>/dev/null
}

# Back to the old version: its image and unit, and the database as it was before (a new version may have migrated it
# already, which the old one cannot read).
undo_update() {  # "wait" to wait for the health check
    [ "$update_restarted" = no ] || systemctl --user stop "$SERVICE" || true
    if [ "$swapped" = yes ]; then
        put_unit "$work/old.container"
        swapped=no
    fi
    if [ "$retagged" = yes ]; then
        podman tag "$update_old_id" "$update_image" || log "could not tag $update_old_id as $update_image again"
        retagged=no
    fi
    if [ -n "$backup" ] && [ "$update_restarted" = yes ]; then
        if cp "$update_data/backups/$backup" "$update_data/photobook.sqlite3.restored" \
            && mv -f "$update_data/photobook.sqlite3.restored" "$update_data/photobook.sqlite3"; then
            rm -f "$update_data/photobook.sqlite3-wal" "$update_data/photobook.sqlite3-shm"
        else
            log "could not put back the database from backups/$backup"
        fi
    fi
    updating=no
    [ "$update_restarted" = yes ] || return 0  # the old version still runs

    update_restarted=no
    if [ "${1:-}" = wait ]; then
        restart_and_wait "$UPDATE_WAIT" \
            || log "the old version does not start either; see journalctl --user -u $SERVICE"
    else
        systemctl --user daemon-reload
        systemctl --user restart "$SERVICE"
    fi
}

# The helper and its units from the new image, renamed over the old ones: the running script keeps reading its own.
refresh_helper() {  # image
    mkdir -p "$(dirname "$HELPER")" "$SYSTEMD_USER_DIR"
    for file in manage.sh photobook-db-manage.path photobook-db-manage.service; do
        case $file in
            manage.sh) target=$HELPER ;;
            *) target=$SYSTEMD_USER_DIR/$file ;;
        esac
        if podman run --rm --entrypoint cat "$1" "/usr/share/photobook-db/host/$file" >"$target.new" 2>/dev/null \
            && [ -s "$target.new" ]; then
            [ "$file" != manage.sh ] || chmod 755 "$target.new"
            mv -f "$target.new" "$target"
        else
            rm -f "$target.new"
            log "the new image has no $file; the helper stays as it is"
            return 0
        fi
    done
    systemctl --user daemon-reload || true
}

# The newest backups stay; older ones go.
prune_backups() {
    # shellcheck disable=SC2012  # the backups' own names, without spaces
    ls -1t "$update_data"/backups/photobook-*.sqlite3 2>/dev/null | tail -n +$((BACKUPS_KEPT + 1)) \
        | while IFS= read -r old_backup; do rm -f "$old_backup"; done
}

update_server() {  # the version to update to
    version=$1
    case $version in
        [0-9]*.[0-9]*.[0-9]*) ;;
        *) finish refused "$(shown "$version") is not a version."; return ;;
    esac
    case $version in
        *[!0-9A-Za-z.-]*) finish refused "$(shown "$version") is not a version."; return ;;
    esac

    image=$(unit_value Image)
    name=${image##*/}
    case $image in
        "" | localhost/*)
            finish refused "The server's image ${image:-(none)} is not from a registry; update it by hand."
            return
            ;;
    esac
    case $name in
        *@*) finish refused "The unit names the image by its digest; update it by hand."; return ;;
        *:*) repository=${image%:*}; tag=${name##*:} ;;
        *) repository=$image; tag=latest ;;
    esac
    # The unit keeps its kind of tag: latest is pulled again, a pinned release moves to the new one. It keeps its
    # edition too: the auto-tagging one's suffix comes off first, else 0.3.3-autotag would look like the version 0.3.3.
    edition=
    case $tag in
        *-autotag) edition=-autotag ;;
    esac
    major_minor=${version%%.*}.$(printf '%s' "${version#*.}" | cut -d . -f 1)
    case ${tag%"$edition"} in
        latest) target=$image ;;
        [0-9]*.[0-9]*.[0-9]*) target=$repository:$version$edition ;;
        [0-9]*.[0-9]*) target=$repository:$major_minor$edition ;;
        *) finish refused "The unit's image tag $tag is neither latest nor a version; update it by hand."; return ;;
    esac
    update_data=$(volume_source /data)
    case $update_data in
        /*) ;;
        *) finish refused "The database is in the Podman volume $(shown "$update_data"); update it by hand."; return ;;
    esac

    update_old_id=$(podman container inspect --format '{{.Image}}' "$SERVICE" 2>/dev/null || true)
    if [ -z "$update_old_id" ]; then
        finish refused "The server is not running, so it cannot back up its database; start it first."
        return
    fi

    log "updating from image $update_old_id to $target"
    phase=downloading
    write_status
    if ! podman pull -q "$target" >"$work/pull.out" 2>&1; then
        log "pull: $(head -c 2000 "$work/pull.out")"
        finish refused "Downloading $target failed; nothing was changed."
        return
    fi
    update_image=$image
    updating=yes
    [ "$target" != "$image" ] || retagged=yes
    new_id=$(podman image inspect --format '{{.Id}}' "$target")
    if [ "$new_id" = "$update_old_id" ]; then
        retagged=no
        updating=no
        finish refused "The server runs $target already; nothing was changed."
        return
    fi

    cp -p "$UNIT" "$work/old.container"
    if [ "$target" != "$image" ]; then
        mkdir "$work/unit"
        awk -v line="Image=$target" '/^Image=/ { print line; next } { print }' "$UNIT" >"$work/unit/$SERVICE.container"
        if ! unit_is_valid "$work/unit/$SERVICE.container"; then
            log "quadlet: $(head -c 2000 "$work/quadlet.out")"
            updating=no
            finish refused "Quadlet does not accept the unit with the image $target; nothing was changed."
            return
        fi
    fi

    phase="backing up"
    write_status
    if ! backup=$(podman exec "$SERVICE" python3 -c "$BACKUP_PYTHON" 2>"$work/backup.err"); then
        log "backup: $(head -c 2000 "$work/backup.err")"
        backup=""
        undo_update
        finish failed "The database could not be backed up; the server runs the old version as before."
        return
    fi
    case $backup in
        photobook-*.sqlite3) ;;
        *)
            log "backup: an unexpected name $(shown "$backup")"
            backup=""
            undo_update
            finish failed "The database could not be backed up; the server runs the old version as before."
            return
            ;;
    esac
    log "backed up the database to backups/$backup"

    phase=starting
    write_status
    update_restarted=yes
    if [ "$target" != "$image" ]; then
        swapped=yes
        put_unit "$work/unit/$SERVICE.container"
    fi
    if ! restart_and_wait "$UPDATE_WAIT"; then
        undo_update wait
        finish failed "photobook-db $version did not start; the old version and its database are back."
        return
    fi
    swapped=no
    retagged=no
    updating=no
    update_restarted=no

    running=$(server_version || true)
    prune_backups
    refresh_helper "$target"
    finish "done" "photobook-db is updated to ${running:-$version}." \
        "The database as it was before is in $update_data/backups/$backup."
}

# --- A request from start to end

# Whatever stops the helper halfway, the server is not left with a unit it may not start with, and status.json
# does not stay "working".
on_exit() {
    code=$?
    set +e
    if [ -n "$move_mode" ]; then
        log "stopped halfway (exit $code); putting the $move_old back"
        undo_move
    elif [ "$updating" = yes ]; then
        log "stopped halfway (exit $code); putting the old version back"
        undo_update
    elif [ "$swapped" = yes ]; then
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
request_value=$(request_field value)
[ -n "$request_kind" ] || request_kind=none
log "request ${request_id:-without id}: $request_kind $(shown "$request_value")"

if [ ! -f "$UNIT" ]; then
    finish refused "There is no unit $UNIT to change."
    exit 0
fi

state=working
write_status
case $request_kind in
    port) change_port "$request_value" ;;
    library_dir) move_folder /library "$request_value" ;;
    data_dir) move_folder /data "$request_value" ;;
    update) update_server "$request_value" ;;
    *) finish refused "The helper does not know the request \"$request_kind\"." ;;
esac
