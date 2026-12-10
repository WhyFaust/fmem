#!/bin/sh
root=${PLUGIN_ROOT:-}
if [ -n "$root" ]; then
    binary=$root/fmem
    if [ ! -x "$binary" ] || [ -L "$binary" ]; then
        operation=--runtime-path
        [ "$1" != 'SessionStart' ] || operation=--prepare-runtime
        binary=$(/bin/sh "$root/launchers/fmem.sh" "$operation") || binary=
    fi
    if [ "$1" = 'SessionStart' ]; then
        if [ -z "$binary" ]; then
            command -p cat "$root/hooks/runtime-unavailable.json"
            exit 0
        fi
    elif [ -n "$binary" ]; then
        if [ "$1" = 'WorkerHook' ]; then
            exec "$binary" codex worker-hook
        fi
        exec "$binary" codex hook "$1"
    fi
fi
printf '%s\n' '{}'
