#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(command -p dirname -- "$0")/.." && pwd -P)
is_runtime() { [ -f "$1" ] && [ -x "$1" ] && [ ! -L "$1" ]; }

version=$(LC_ALL=C command -p sed -nE 's/^[[:space:]]*"version":[[:space:]]*"([^"]+)",?[[:space:]]*$/\1/p' "$root/.codex-plugin/plugin.json")
[ "$(printf '%s\n' "$version" | command -p wc -l)" -eq 1 ] &&
    printf '%s\n' "$version" | LC_ALL=C command -p grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' ||
    { printf '%s\n' 'fmem: invalid plugin version' >&2; exit 1; }

case "$(command -p uname -sm)" in
    'Linux x86_64') target=x86_64-unknown-linux-gnu ;;
    'Darwin arm64') target=aarch64-apple-darwin ;;
    'Darwin x86_64')
        target=x86_64-apple-darwin
        if [ "$(/usr/sbin/sysctl -in sysctl.proc_translated 2>/dev/null || :)" = 1 ]; then
            target=aarch64-apple-darwin
        fi
        ;;
    *) printf '%s\n' 'fmem: unsupported OS or architecture' >&2; exit 1 ;;
esac
home=${CODEX_HOME:-${HOME:?}/.codex}
case "$home" in /*) ;; *) home=$PWD/$home ;; esac
directory=$home/fmem/runtime/$version/$target
binary=$directory/fmem
if is_runtime "$root/fmem"; then
    binary=$root/fmem
fi

install_runtime() (
    umask 077
    mkdir -p "$directory"
    staging=$(mktemp -d "$directory/.download.XXXXXXXX")
    trap 'rm -rf -- "$staging"' EXIT
    trap 'exit 1' HUP INT TERM
    archive=fmem-$target.zip
    url=https://github.com/WhyFaust/fmem/releases/download/v$version
    set -- --proto '=https' --proto-redir '=https' --fail --silent --show-error --location --connect-timeout 8 --speed-limit 1024 --speed-time 12
    curl -q "$@" --max-time 20 --max-filesize 8192 "$url/SHA256SUMS" --output "$staging/sums"
    expected=$(LC_ALL=C awk -v asset="$archive" '$2 == asset && NF == 2 { count++; print $1 } END { if (count != 1) exit 1 }' "$staging/sums")
    printf '%s\n' "$expected" | LC_ALL=C command -p grep -Eq '^[0-9a-f]{64}$'
    curl -q "$@" --max-time 120 --max-filesize 67108864 "$url/$archive" --output "$staging/archive.zip"
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum < "$staging/archive.zip")
    else
        actual=$(shasum -a 256 < "$staging/archive.zip")
    fi
    [ "${actual%% *}" = "$expected" ] || { printf '%s\n' 'fmem: archive checksum mismatch' >&2; exit 1; }
    unzip -p "$staging/archive.zip" fmem > "$staging/fmem"
    [ -s "$staging/fmem" ]
    chmod 700 "$staging/fmem"
    [ "$("$staging/fmem" --version)" = "fmem $version" ]
    if [ -e "$binary" ] || [ -L "$binary" ]; then
        is_runtime "$binary"
    else
        mv -f "$staging/fmem" "$binary"
    fi
)

prepare_runtime() {
    if is_runtime "$binary"; then
        if [ "$binary" = "$root/fmem" ] ||
            { observed=$("$binary" --version 2>/dev/null) && [ "$observed" = "fmem $version" ]; }; then
            return
        fi
        rm -f -- "$binary"
    fi
    install_runtime
}

case "${1:-}" in
    --runtime-path)
        [ "$#" -eq 1 ] && is_runtime "$binary" || exit 1
        printf '%s\n' "$binary" ;;
    --prepare-runtime)
        [ "$#" -eq 1 ] || exit 1
        prepare_runtime
        printf '%s\n' "$binary" ;;
    *)
        is_runtime "$binary" || install_runtime
        exec "$binary" "$@" ;;
esac
