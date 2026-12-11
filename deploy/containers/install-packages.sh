#!/bin/sh
set -eu
profile=${1:?Usage: install-packages.sh runtime|media|build}
case "$profile" in runtime|media|build) ;; *) echo "Unknown profile" >&2; exit 2 ;; esac
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
arch=$(apk --print-arch)
case "$arch" in x86_64|aarch64) ;; *) echo "Unsupported architecture" >&2; exit 2 ;; esac
lock="$root/$profile-$arch.lock"
test -s "$lock"
cache=$(mktemp -d)
trap 'rm -rf "$cache"' EXIT HUP INT TERM
test "$(awk 'NF && $1 !~ /^#/ {print $1}' /etc/apk/repositories)" = 'https://apk.cgr.dev/chainguard'

retry_fetch() {
    attempt=1
    while ! "$@"; do
        if test "$attempt" -ge 3; then
            echo 'Package fetch failed after three attempts' >&2
            return 1
        fi
        echo 'Package fetch failed; retrying with the same authenticated cache' >&2
        sleep "$((attempt * 2))"
        attempt=$((attempt + 1))
    done
}

mkdir -p "$cache/apks" "$cache/verified"
: > "$cache/names"
set --
while read -r digest name extra; do
    test -z "$extra"
    test "${#digest}" -eq 64
    case "$digest" in *[!0-9a-f]*) echo "Invalid APK digest" >&2; exit 2 ;; esac
    case "$name" in ''|*[!a-zA-Z0-9+_.-]*|.*) echo "Invalid APK filename" >&2; exit 2 ;; esac
    case "$name" in *.apk) ;; *) echo "Invalid APK extension" >&2; exit 2 ;; esac
    stem=${name%.apk}
    release=${stem##*-}
    prefix=${stem%-*}
    version=${prefix##*-}
    package=${prefix%-*}
    case "$release" in r[0-9]*) ;; *) echo "Invalid APK release" >&2; exit 2 ;; esac
    case "$version" in [0-9]*) ;; *) echo "Invalid APK version" >&2; exit 2 ;; esac
    set -- "$@" "$package=$version-$release"
    printf '%s\n' "$name" >> "$cache/names"
done < "$lock"
# apk.cgr.dev is the reviewed source. packages.wolfi.dev/os serves byte-identical files and is used
# only when the Chainguard download fails or leaves out a pinned file (Chainguard withdraws old
# releases that Wolfi keeps): its index is checked against the Wolfi key in keys/, and every package
# still has to match the SHA-256 pins in the lock below.
sort "$cache/names" > "$cache/expected"
repo_opts=
fetch_packages() {
    rm -rf "$cache/apks" "$cache/verified" && mkdir -p "$cache/apks" "$cache/verified" || return 1
    retry_fetch apk update --cache-dir "$cache/apks" $repo_opts || return 1
    for index in "$cache"/apks/APKINDEX.*.tar.gz; do apk verify $repo_opts "$index" || return 1; done
    retry_fetch apk cache --cache-dir "$cache/apks" $repo_opts download "$@" || return 1
    for archive in "$cache"/apks/*.apk; do
        name=${archive##*/}
        stem=${name%.apk}
        suffix=${stem##*.}
        test "${#suffix}" -eq 8 || { echo "Invalid APK cache filename" >&2; exit 2; }
        case "$suffix" in *[!0-9a-f]*) echo "Invalid APK cache filename" >&2; exit 2 ;; esac
        ln "$archive" "$cache/verified/${stem%.*}.apk" || return 1
    done
    ls "$cache/verified" | sort > "$cache/actual"
    if ! cmp -s "$cache/expected" "$cache/actual"; then
        echo 'Downloaded package set differs from the lock:' >&2
        diff "$cache/expected" "$cache/actual" >&2 || true
        return 1
    fi
}
if ! fetch_packages "$@"; then
    echo 'Chainguard package download failed; using the Wolfi mirror with the same pinned hashes' >&2
    mkdir "$cache/keys"
    cp /etc/apk/keys/*.rsa.pub "$root/keys/wolfi-signing.rsa.pub" "$cache/keys/"
    repo_opts="--repositories-file /dev/null --repository https://packages.wolfi.dev/os --keys-dir $cache/keys"
    fetch_packages "$@"
fi
(
    cd "$cache/verified"
    sha256sum -c "$lock"
)
apk add --no-network --cache-dir "$cache/apks" $repo_opts "$@"
