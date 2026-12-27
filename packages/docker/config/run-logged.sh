#!/bin/bash
# Run one service with its output labelled and kept in /data/logs, and let it stop cleanly.
#
# Usage: run-logged LABEL COMMAND [ARGS...]
#
# supervisord signals only the process it started and counts the program as stopped
# when that process ends. With `bash -c 'exec cmd | log-prefix x'` that process is a
# shell which dies on SIGTERM at once, so the service never heard of the stop and was
# killed with the container. This script is that process instead: it passes the signal
# on, waits for the service to finish, then waits for its last lines to be written.
#
# Do not set stopasgroup=true for a program run through this: the log pipe would be
# stopped first and the service would write its last lines into a closed pipe.
#
# The other way round, the service never outlives this script, however it dies. An
# orphan would keep its port, and every restart would fail on it. Three parts, none of
# which has to run code in a script that was just killed:
#   - the kernel kills the service when this script dies (setpriv --pdeathsig);
#   - that reaches neither the service's own children nor a program with file
#     capabilities (nginx), so a guard waits on a pipe that closes when this script is
#     gone, and kills the service's whole process group;
#   - the guard holds a lock until that group is gone, and the next start waits for it.
# Killing the guard first and then this script leaves only the kernel's tie: nginx and
# children of a service can survive that.
# The user must not change after this point: a change of user clears the kernel's tie.
# supervisord already runs as the service's user, so nothing here does.

label="$1"
shift

child=""
stopping=""
signalled=""
forward_stop() {
    stopping=1
    signalled=1
    [ -n "$child" ] && kill -TERM "$child" 2>/dev/null
}
trap forward_stop TERM INT

# Descriptor 5: the lock, shared with the guard. Without the directory there is no wait.
if { exec 5>"${RUN_LOGGED_LOCK_DIR:-/run/chaoscypher}/run-logged-$label.lock"; } 2>/dev/null; then
    flock -w 15 5 || echo "[$label] the previous process is still there, starting anyway" >&2
fi

# Descriptor 4: the pipe to the guard. Only this script may hold its writing end, so it
# is closed for everything started below. The guard has a session of its own, or a
# SIGKILL for this script's group (killasgroup) would take it too. And it is not a
# child of this script (--fork): bash can lose the end of a service that stops at the
# moment a signal arrives, and `wait` then blocks until any child ends. The guard only
# ends after this script, so the two would wait for each other.
# shellcheck disable=SC2016  # expanded by the guard's own shell
exec 4> >(exec setsid --fork bash -c '
    read -r service || exit 0
    # A line is a normal end: this script has killed what was left, so only wait for it.
    if read -r _; then signal=0; else signal=KILL; fi
    for _ in {1..200}; do
        kill -s "$signal" -- "-$service" || break
        sleep 0.05
    done
' "guard-$label" >/dev/null 2>&1)

exec 3> >(exec 4>&- 5>&- log-prefix "$label")
logger=$!

# From here the shell itself has nothing to say; without this its own unlabelled
# "Killed" line can reach the container log when a service crashes.
exec 2>/dev/null

# setsid gives the service a process group of its own. The inner shell covers a death of
# this script before the kernel's tie was set: then its parent is already another one.
# A shell starts background programs with INT and QUIT ignored; env puts them back.
# shellcheck disable=SC2016  # expanded by the inner shell
setpriv --pdeathsig KILL setsid bash -c '
    [ "$PPID" = "$1" ] || exit 1
    shift
    exec env --default-signal=INT,QUIT "$@"
' "$label" "$$" "$@" >&3 2>&1 3>&- 4>&- 5>&- &
child=$!
echo "$child" >&4
exec 3>&-
# A stop that came before the service was started has not been passed on yet.
[ -n "$stopping" ] && kill -TERM "$child"

# A signal also ends `wait`, with 128+n, so that answer is not the service's exit code:
# ask again until a wait ran without one. 127 means the code was already collected, and
# 255 (a literal -1 in bash 5.2) after a signal most likely that bash lost it (see
# above): neither replaces a code that is known. What it means is decided at the end,
# not here: bash can give it before it has run the trap that notes the stop.
code=""
lost=""
while true; do
    signalled=""
    wait "$child"
    status=$?
    case "$status" in
        127) ;;
        255 | -1) lost=1 ;;
        *) code=$status ;;
    esac
    [ -n "$signalled" ] && continue
    # The trap can also run only after these lines, so a service that is still there is
    # asked again, or it would be killed below in the middle of its stop.
    [ "$status" -ne 127 ] && kill -0 "$child" && continue
    break
done

# What the service left behind goes with it. It may hold the log pipe, and the wait for
# the logger would then never end.
kill -KILL -- "-$child"

while kill -0 "$logger"; do
    wait "$logger"
done
trap '' PIPE  # should the guard be gone already
echo ended >&4
if [ -z "$code" ]; then
    if [ -n "$stopping" ]; then
        code=143  # stopped, and its own code is not known
    elif [ -n "$lost" ]; then
        code=255  # no stop: the service's own code
    else
        code=127
    fi
fi
exit "$code"
